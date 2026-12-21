/** Page header, empty states, errors, step lists, copy buttons and status badges. */
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../../api/client";
import { Badge, Button, ButtonLink, cx, Dot, type Tone } from "./primitives";
import { Icon, useReducedMotion } from "./icons";
import { useCanEdit } from "../../lib/role";

export function PageHeader({
  title,
  question,
  actions,
  children,
}: {
  title: ReactNode;
  question?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="mb-7 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        <h1 className="text-[34px]">{title}</h1>
        {question && <p className="mt-2 text-muted max-w-[68ch]">{question}</p>}
        {children}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

export function SectionTitle({ children, aside, id }: { children: ReactNode; aside?: ReactNode; id?: string }) {
  return (
    <div className="mb-3 flex items-baseline justify-between gap-3">
      <h2 id={id} className="text-[18px] tracking-[-0.015em]">
        {children}
      </h2>
      {aside && <div className="text-[13px] text-muted">{aside}</div>}
    </div>
  );
}

/** An empty list says what to do next, with a button. */
export function Empty({
  title,
  text,
  action,
}: {
  title: string;
  text: ReactNode;
  /** `edits`: the action changes something, so viewers don't get it (lib/role.tsx). */
  action?: { label: string; to?: string; onClick?: () => void; edits?: boolean };
}) {
  return (
    <div className="px-6 py-10 text-center">
      <EmptyMark />
      <p className="mt-3 font-display text-[17px] font-bold text-ink">{title}</p>
      <p className="mx-auto mt-1 max-w-[52ch] text-muted">{text}</p>
      {action && (
        <div className="mt-5">
          {action.to ? (
            <ButtonLink to={action.to} edits={action.edits}>
              {action.label}
            </ButtonLink>
          ) : (
            <Button onClick={action.onClick} edits={action.edits}>
              {action.label}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

function EmptyMark() {
  return (
    <svg viewBox="0 0 48 48" className="mx-auto size-10 text-faint" aria-hidden="true">
      <rect x="6" y="10" width="36" height="28" rx="5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeDasharray="3 3" />
      <path d="M18 24h12M24 18v12" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}

/**
 * An error says what failed, why, and who can fix it.
 * `what` is the action ("Saving the server"); the detail comes from the backend.
 */
export function ErrorBox({
  error,
  what,
  who,
  onRetry,
  className,
}: {
  error: unknown;
  what: string;
  who?: ReactNode;
  onRetry?: () => void;
  className?: string;
}) {
  if (!error) return null;
  const detail = errorText(error);
  const status = error instanceof ApiError ? error.status : 0;
  const fixer =
    who ??
    (status === 0 || status >= 500
      ? "Whoever runs the gateway can check its logs."
      : status === 403
        ? "Reload the page. If it keeps happening, the gateway's allowed hosts or UI address may be wrong."
        : status === 409 || status === 400 || status === 422
          ? "You can fix this here: change the values above and try again."
          : null);
  return (
    <div role="alert" className={cx("rounded-xl border border-[color-mix(in_srgb,var(--bad)_40%,transparent)] bg-bad-soft px-4 py-3", className)}>
      <p className="font-medium text-bad">{what} didn't work.</p>
      <p className="mt-1 whitespace-pre-line text-ink">{detail}</p>
      {fixer && <p className="mt-1 text-[13px] text-muted">{fixer}</p>}
      {onRetry && (
        <Button variant="quiet" size="sm" className="mt-3" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  );
}

function errorText(error: unknown): string {
  return error instanceof ApiError ? error.detail : error instanceof Error ? error.message : String(error);
}

/**
 * A background refresh failed, but the page still has what it loaded before: one
 * line above the content instead of an error page, so an open dialog and what was
 * typed in it stay. Gone once a refresh works again.
 */
export function RefreshError({ error, what, className = "mb-4" }: { error: unknown; what: string; className?: string }) {
  if (!error) return null;
  return (
    <p role="status" className={cx(className, "rounded-lg border border-[color-mix(in_srgb,var(--warn)_40%,transparent)] bg-warn-soft px-3 py-2 text-[13px] text-ink")}>
      Refreshing {what} didn't work ({errorText(error)}). This shows what was loaded before; it tries again by itself.
    </p>
  );
}

/**
 * The end of a page that can be deleted: set apart from everything above, with
 * what deleting does in a sentence, and the button. `why`: it can't be deleted
 * here; the button is off and the reason shows instead.
 */
export function DangerZone({ title, text, action, onAction, why }: { title: string; text: ReactNode; action: string; onAction: () => void; why?: string }) {
  const id = useId();
  const canEdit = useCanEdit();
  return (
    <section
      aria-labelledby={id}
      className="glass mt-10 p-5"
      // Inline: .glass sets its border and background outside Tailwind's layers.
      style={{
        borderColor: "color-mix(in srgb, var(--bad) 40%, transparent)",
        background: "linear-gradient(135deg, var(--bad-soft), transparent 60%), var(--glass)",
      }}
    >
      <div className="flex flex-wrap items-center gap-4">
        <span className="grid size-10 flex-none place-items-center rounded-full border border-[color-mix(in_srgb,var(--bad)_35%,transparent)] bg-bad-soft text-bad" aria-hidden="true">
          <Icon name="trash" still />
        </span>
        <div className="min-w-0 flex-1 basis-[28ch]">
          <h2 id={id} className="text-[17px] tracking-[-0.015em]">
            {title}
          </h2>
          <p className="mt-1 max-w-[68ch] text-[13.5px] text-muted">{text}</p>
          {why && <p className="mt-2 max-w-[68ch] text-[13px] text-warn">{why}</p>}
        </div>
        <Button variant="danger" onClick={onAction} disabled={!!why} edits>
          {canEdit && <Icon name="trash" className="size-4" />}
          {action}
        </Button>
      </div>
    </section>
  );
}

export function Notice({ tone = "info", children, title }: { tone?: "info" | "warn" | "ok"; children: ReactNode; title?: ReactNode }) {
  const cls = {
    info: "border-[color-mix(in_srgb,var(--info)_35%,transparent)] bg-info-soft",
    warn: "border-[color-mix(in_srgb,var(--warn)_40%,transparent)] bg-warn-soft",
    ok: "border-[color-mix(in_srgb,var(--ok)_35%,transparent)] bg-ok-soft",
  }[tone];
  const head = { info: "text-info", warn: "text-warn", ok: "text-ok" }[tone];
  return (
    <div className={cx("rounded-xl border px-4 py-3", cls)}>
      {title && <p className={cx("font-medium", head)}>{title}</p>}
      <div className="text-ink">{children}</div>
    </div>
  );
}

export function Tick({ delay = 0 }: { delay?: number }) {
  return (
    <svg className="tick size-[18px] text-ok" viewBox="0 0 20 20" aria-hidden="true" style={{ ["--d" as string]: `${delay}ms` }}>
      <circle cx="10" cy="10" r="9" fill="var(--ok-soft)" stroke="currentColor" strokeOpacity=".5" />
      <path d="M5.8 10.4 8.6 13.2 14.4 7.2" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function Cross({ delay = 0 }: { delay?: number }) {
  return (
    <svg className="shake size-[18px] text-bad" viewBox="0 0 20 20" aria-hidden="true" style={{ ["--d" as string]: `${delay}ms` }}>
      <circle cx="10" cy="10" r="9" fill="var(--bad-soft)" stroke="currentColor" strokeOpacity=".5" />
      <path d="M7 7l6 6M13 7l-6 6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}

/** Steps with ✓/✗ that appear one by one; the hint sits under a failed step. */
export function StepList({ steps, animate = true }: { steps: { ok: boolean; text: string; hint?: string | null }[]; animate?: boolean }) {
  return (
    <ol className="grid gap-0">
      {steps.map((s, i) => {
        const delay = animate ? i * 220 : 0;
        return (
          <li
            key={i}
            className={cx("relative flex gap-3 pb-3 last:pb-0", animate && "step-in")}
            style={animate ? { animationDelay: `${delay}ms` } : undefined}
          >
            {i < steps.length - 1 && <span className="absolute left-[8.5px] top-6 bottom-0 w-px bg-rule" aria-hidden="true" />}
            <span className="relative mt-0.5 flex-none">{s.ok ? <Tick delay={delay + 120} /> : <Cross delay={delay + 120} />}</span>
            <div className="min-w-0">
              <span className="visually-hidden">{s.ok ? "Worked: " : "Failed: "}</span>
              <span className={cx(s.ok ? "text-ink" : "text-bad font-medium")}>{s.text}</span>
              {s.hint && <p className="mt-1 whitespace-pre-line text-[13px] text-muted">{s.hint}</p>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

/**
 * Copy to clipboard; the icon morphs into a tick and the button turns green for
 * a moment. Screen readers hear "Copied" from a live region, while the button
 * keeps its name. `iconOnly` is a square icon button: 32 px with a mouse, 44 px
 * on touch screens, named by `label` and with it as a tooltip.
 */
export function CopyButton({ text, label = "Copy", className, iconOnly }: { text: string; label?: string; className?: string; iconOnly?: boolean }) {
  const [done, setDone] = useState(false);
  const reduced = useReducedMotion();
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Clipboard API needs a secure context; fall back to a hidden textarea.
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    setDone(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setDone(false), 1600);
  };
  return (
    <Button
      variant="quiet"
      size={iconOnly ? "icon" : "sm"}
      onClick={copy}
      className={cx(done && "border-ok text-ok", className)}
      aria-label={label}
      title={iconOnly ? (done ? "Copied" : label) : undefined}
      data-copied={done || undefined}
    >
      {/* The sheets shrink away and a tick draws in (index.css, "Copy"); instant with reduced motion. */}
      <svg viewBox="0 0 16 16" className={cx("copy-glyph size-4 flex-none", !reduced && "morph")} aria-hidden="true">
        <g className="copy-sheets">
          <rect x="5.5" y="5.5" width="8" height="8.5" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
          <path d="M3 10.5V3.5A1.5 1.5 0 0 1 4.5 2h6" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </g>
        <path className="copy-tick" pathLength={1} d="M3.5 8.5 6.5 11.5 12.5 5" fill="none" stroke="var(--ok)" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      {!iconOnly && <span aria-hidden="true">{done ? "Copied" : label}</span>}
      <span className="visually-hidden" role="status">
        {done ? "Copied" : ""}
      </span>
    </Button>
  );
}

/**
 * An address or other long value on one line: it never breaks mid-word, a long
 * one is cut with "…", the whole value is in the tooltip, and Copy takes all of it.
 */
export function OneLine({ value, copyLabel = "Copy" }: { value: string | null | undefined; copyLabel?: string }) {
  if (!value) return <span className="text-muted">–</span>;
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <code title={value} className="min-w-0 flex-1 truncate font-mono text-[12.5px] text-ink">
        {value}
      </code>
      <CopyButton text={value} label={copyLabel} iconOnly />
    </span>
  );
}

export function CodeBlock({ code, label }: { code: string; label: string }) {
  return (
    <div className="overflow-hidden rounded-lg border border-rule bg-[var(--glass-strong)]">
      <div className="flex items-center justify-between gap-3 border-b border-rule px-3 py-1.5">
        <span className="text-[12.5px] text-muted">{label}</span>
        <CopyButton text={code} />
      </div>
      <pre className="overflow-x-auto p-4 font-mono text-[12.5px] leading-relaxed text-ink" aria-label={label} tabIndex={0}>
        {code}
      </pre>
    </div>
  );
}

/** A number that counts up when it first appears (static with reduced motion). */
export function CountUp({ value, format = (n) => n.toLocaleString() }: { value: number; format?: (n: number) => string }) {
  const [shown, setShown] = useState(value);
  const from = useRef(0);
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setShown(value);
      from.current = value;
      return;
    }
    const start = performance.now();
    const a = from.current;
    let frame = 0;
    const tick = (now: number) => {
      const t = Math.min(1, (now - start) / 700);
      const eased = 1 - Math.pow(1 - t, 3);
      setShown(a + (value - a) * eased);
      if (t < 1) frame = requestAnimationFrame(tick);
      else from.current = value;
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return <>{format(Number.isInteger(value) ? Math.round(shown) : shown)}</>;
}

const SERVER_STATUS: Record<string, { tone: Tone; label: string; pulse?: boolean }> = {
  up: { tone: "ok", label: "Working", pulse: true },
  down: { tone: "bad", label: "Down", pulse: true },
  sign_in_failed: { tone: "bad", label: "Can't sign in", pulse: true },
  new: { tone: "info", label: "Checking" },
};

export function ServerStatus({ status, state }: { status: string; state?: string }) {
  if (state === "draft") return <Badge tone="warn">Draft</Badge>;
  if (state === "off")
    return (
      <Badge tone="neutral">
        <Dot tone="neutral" /> Off
      </Badge>
    );
  const s = SERVER_STATUS[status] ?? { tone: "neutral" as Tone, label: status };
  return (
    <Badge tone={s.tone}>
      <Dot tone={s.tone} pulse={s.pulse} breathe={status === "new"} /> {s.label}
    </Badge>
  );
}

/**
 * Call results in three groups: ok (green), refused by the gateway (amber) and
 * errors (red). The errors are the ones the stats count as errors
 * (src/mcpgw/api/activity.py, _ERRORS).
 */
export type ResultKind = "ok" | "refused" | "error";
const KIND_TONE: Record<ResultKind, Tone> = { ok: "ok", refused: "warn", error: "bad" };

export const RESULTS: Record<string, { kind: ResultKind; label: string }> = {
  ok: { kind: "ok", label: "ok" },
  not_allowed: { kind: "refused", label: "not allowed" },
  unknown_tool: { kind: "refused", label: "unknown tool" },
  needs_review: { kind: "refused", label: "needs review" },
  limited: { kind: "refused", label: "limited" },
  tool_error: { kind: "error", label: "tool error" },
  server_down: { kind: "error", label: "server down" },
  sign_in_failed: { kind: "error", label: "sign-in failed" },
  stale: { kind: "error", label: "stale" },
  timeout: { kind: "error", label: "timeout" },
  blocked: { kind: "error", label: "blocked" },
  upstream_error: { kind: "error", label: "upstream error" },
  too_large: { kind: "error", label: "result too large" },
  bad_encoding: { kind: "error", label: "compressed answer" },
  // Something failed inside the gateway itself; its own log has the details.
  error: { kind: "error", label: "gateway error" },
  // The caller went away mid-call (an app hung up, or Cancel on Try it).
  cancelled: { kind: "refused", label: "cancelled" },
};

export function resultKind(result: string): ResultKind | null {
  return RESULTS[result]?.kind ?? null;
}

export function ResultBadge({ result }: { result: string }) {
  const r = RESULTS[result];
  return <Badge tone={r ? KIND_TONE[r.kind] : "neutral"}>{r?.label ?? result}</Badge>;
}

/**
 * A tool's state (/api/tools) or a definition's state (/api/servers/{name}).
 * `rejected` is both: a rejected or withdrawn definition, and a tool with only
 * such definitions and none waiting. Apps see neither.
 */
export function ToolState({ state }: { state: string }) {
  const map: Record<string, { tone: Tone; label: string }> = {
    approved: { tone: "ok", label: "approved" },
    ok: { tone: "ok", label: "available" },
    pending: { tone: "info", label: "waiting for review" },
    needs_review: { tone: "info", label: "waiting for review" },
    rejected: { tone: "neutral", label: "rejected" },
    server_down: { tone: "bad", label: "server down" },
    sign_in_failed: { tone: "bad", label: "can't sign in" },
    blocked: { tone: "bad", label: "blocked" },
  };
  const s = map[state] ?? { tone: "neutral" as Tone, label: state };
  return <Badge tone={s.tone}>{s.label}</Badge>;
}

export function ChangesData() {
  return (
    <Badge tone="warn" title="The server doesn't say this tool is read-only, so it may change or delete data.">
      may change data
    </Badge>
  );
}
