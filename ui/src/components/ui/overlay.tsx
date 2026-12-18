/**
 * Dialog, accordion, tabs and toasts.
 *
 * The dialog uses the native <dialog> element with showModal(): the browser makes
 * the rest of the page inert (focus stays inside), Esc closes it, and focus goes
 * back to the element that opened it.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { Button, cx } from "./primitives";

const FOCUSABLE = 'a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"])';

/**
 * The browser keeps focus out of the page behind a modal dialog, but Tab can
 * still leave for the address bar; keep it cycling inside the dialog instead.
 */
function trapTab(e: KeyboardEvent<HTMLDialogElement>, dialog: HTMLDialogElement | null) {
  if (e.key !== "Tab" || !dialog) return;
  const items = [...dialog.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => !el.hasAttribute("disabled") && el.offsetParent !== null);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
}

export function Dialog({
  open,
  onClose,
  title,
  children,
  footer,
  wide,
  dismissible = true,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
  /** false: Esc and backdrop clicks don't close it (for a key shown only once). */
  dismissible?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (open && !el.open) el.showModal();
    if (!open && el.open) el.close();
  }, [open]);
  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onClose={onClose}
      onCancel={(e) => {
        e.preventDefault();
        if (dismissible) onClose();
      }}
      onClick={(e) => {
        if (dismissible && e.target === ref.current) onClose(); // click on the backdrop
      }}
      onKeyDown={(e) => trapTab(e, ref.current)}
      style={wide ? { maxWidth: "min(860px, calc(100vw - 2rem))" } : undefined}
    >
      {open && (
        <div className="glass glass-overlay p-6">
          <h2 id={titleId} className="text-xl mb-4">
            {title}
          </h2>
          <div className="text-[14px]">{children}</div>
          {footer && <div className="mt-6 flex flex-wrap justify-end gap-2">{footer}</div>}
        </div>
      )}
    </dialog>
  );
}

/**
 * A panel that slides in from the left (the menu on narrow screens). Same rules
 * as Dialog: a native modal <dialog>, so the page behind is inert, focus stays
 * inside, Esc and a click beside it close it, and focus returns to the opener.
 */
export function Drawer({ open, onClose, label, children }: { open: boolean; onClose: () => void; label: string; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (open && !el.open) el.showModal();
    if (!open && el.open) el.close();
  }, [open]);
  return (
    <dialog
      ref={ref}
      aria-label={label}
      className="drawer"
      onClose={onClose}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === ref.current) onClose(); // the backdrop
      }}
      onKeyDown={(e) => trapTab(e, ref.current)}
    >
      {open && <div className="glass glass-overlay flex h-full flex-col p-3">{children}</div>}
    </dialog>
  );
}

export function ConfirmDialog({
  open,
  onClose,
  onConfirm,
  title,
  children,
  confirmLabel,
  busy,
  danger = true,
}: {
  open: boolean;
  onClose: () => void;
  onConfirm: () => void;
  title: ReactNode;
  children: ReactNode;
  confirmLabel: string;
  busy?: boolean;
  danger?: boolean;
}) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={title}
      footer={
        <>
          <Button variant="quiet" onClick={onClose} autoFocus>
            Cancel
          </Button>
          <Button variant={danger ? "danger" : "primary"} onClick={onConfirm} busy={busy}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      {children}
    </Dialog>
  );
}

export function Chevron({ className }: { className?: string }) {
  return (
    <svg className={cx("chevron size-4 flex-none text-muted", className)} viewBox="0 0 16 16" aria-hidden="true">
      <path d="M6 3.5 10.5 8 6 12.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/**
 * One accordion item: a real button with aria-expanded / aria-controls, and a
 * panel that animates its height and opacity (CSS grid 0fr → 1fr).
 */
export function Accordion({
  summary,
  children,
  defaultOpen = false,
  open: controlled,
  onToggle,
  className,
  headerClassName,
  bodyClassName,
  aside,
  asideBelow,
  heading,
  region,
}: {
  /** On a phone (under 640 px), put `aside` under the summary instead of beside it, lined up with its text. */
  asideBelow?: boolean;
  /** Wrap the toggle in a heading, so the section shows up in the page outline. */
  heading?: "h2" | "h3";
  /** Mark the panel as a landmark region; only for a few big sections, never list rows. */
  region?: boolean;
  summary: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
  open?: boolean;
  onToggle?: (open: boolean) => void;
  className?: string;
  headerClassName?: string;
  bodyClassName?: string;
  aside?: ReactNode;
}) {
  const [own, setOwn] = useState(defaultOpen);
  const open = controlled ?? own;
  const id = useId();
  const toggle = () => {
    setOwn(!open);
    onToggle?.(!open);
  };
  return (
    <div className={className}>
      <div className={cx("flex items-center gap-3", asideBelow && "flex-wrap gap-y-1.5", headerClassName)}>
        <HeadingWrap as={heading}>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={`${id}-panel`}
          id={`${id}-button`}
          onClick={toggle}
          className="flex min-w-0 flex-1 items-center gap-2.5 rounded-md py-1 text-left"
        >
          <Chevron />
          <span className="min-w-0 flex-1">{summary}</span>
        </button>
        </HeadingWrap>
        {aside && asideBelow ? (
          <div data-aside-below className="flex flex-none basis-full pl-[26px] sm:basis-auto sm:pl-0">
            {aside}
          </div>
        ) : (
          aside
        )}
      </div>
      <div id={`${id}-panel`} role={region ? "region" : undefined} aria-labelledby={region ? `${id}-button` : undefined} className="acc-panel" data-open={open}>
        <div>
          <div className={bodyClassName}>{children}</div>
        </div>
      </div>
    </div>
  );
}

function HeadingWrap({ as, children }: { as?: "h2" | "h3"; children: ReactNode }) {
  if (!as) return <>{children}</>;
  const H = as;
  return <H className="m-0 flex min-w-0 flex-1 font-sans text-[inherit] font-normal tracking-normal">{children}</H>;
}

/** Tabs with arrow-key navigation (WAI-ARIA tabs pattern). */
export function Tabs({
  tabs,
  label,
}: {
  tabs: { id: string; label: string; content: ReactNode }[];
  label: string;
}) {
  const [active, setActive] = useState(tabs[0]?.id);
  const baseId = useId();
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const onKey = (e: KeyboardEvent, index: number) => {
    let next = index;
    if (e.key === "ArrowRight") next = (index + 1) % tabs.length;
    else if (e.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = tabs.length - 1;
    else return;
    e.preventDefault();
    setActive(tabs[next].id);
    refs.current[next]?.focus();
  };
  return (
    <div>
      <div role="tablist" aria-label={label} className="flex gap-1 border-b border-rule">
        {tabs.map((t, i) => {
          const selected = t.id === active;
          return (
            <button
              key={t.id}
              ref={(el) => {
                refs.current[i] = el;
              }}
              role="tab"
              type="button"
              id={`${baseId}-tab-${t.id}`}
              aria-selected={selected}
              aria-controls={`${baseId}-panel-${t.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActive(t.id)}
              onKeyDown={(e) => onKey(e, i)}
              className={cx(
                "relative -mb-px px-3 py-2 text-[13px] font-medium border-b-2 transition-colors",
                selected ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink",
              )}
            >
              {t.label}
            </button>
          );
        })}
      </div>
      {tabs.map((t) => (
        <div
          key={t.id}
          role="tabpanel"
          id={`${baseId}-panel-${t.id}`}
          aria-labelledby={`${baseId}-tab-${t.id}`}
          hidden={t.id !== active}
          tabIndex={0}
          className="pt-3"
        >
          {t.id === active && t.content}
        </div>
      ))}
    </div>
  );
}

type Toast = { id: number; text: string; tone: "ok" | "bad" };
const ToastContext = createContext<(text: string, tone?: "ok" | "bad") => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const show = useCallback((text: string, tone: "ok" | "bad" = "ok") => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, text, tone }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), tone === "bad" ? 8000 : 4000);
  }, []);
  return (
    <ToastContext.Provider value={show}>
      {children}
      <div className="fixed bottom-5 right-5 z-50 grid gap-2 w-[min(380px,calc(100vw-2.5rem))]" aria-live="polite" role="status">
        {toasts.map((t) => (
          <div key={t.id} className="glass glass-overlay toast-in flex items-start gap-3 px-4 py-3 text-[13.5px]">
            <span className={cx("mt-1.5 dot", t.tone === "ok" ? "text-ok" : "text-bad")} aria-hidden="true" />
            <span className="text-ink whitespace-pre-line">{t.text}</span>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export const useToast = () => useContext(ToastContext);
