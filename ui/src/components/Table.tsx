import { useEffect, useRef, useState, type ReactNode, type ThHTMLAttributes, type TdHTMLAttributes } from "react";
import { cx } from "./ui/primitives";

/**
 * Dense, readable tables. Rows never blur; only the panel around them does.
 *
 * One pattern on every screen size: a table too wide for its box scrolls
 * sideways inside it, never the page, and the edge with more columns behind
 * it fades out, so a cut-off column reads as "scroll for more" rather than as
 * broken. The scroll box can then be focused and scrolled with the arrow keys.
 * The scroll box is `relative` so absolutely positioned text inside (the
 * visually hidden column names) is clipped with it instead of stretching the page.
 */
export function Table({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState({ left: false, right: false });
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const update = () => {
      const left = el.scrollLeft > 1;
      const right = el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
      setMore((m) => (m.left === left && m.right === right ? m : { left, right }));
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    const resize = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    resize?.observe(el);
    if (el.firstElementChild) resize?.observe(el.firstElementChild);
    return () => {
      el.removeEventListener("scroll", update);
      resize?.disconnect();
    };
  }, []);
  const scrolls = more.left || more.right;
  return (
    <div
      ref={box}
      className="table-scroll relative overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--focus)]"
      data-more-left={more.left || undefined}
      data-more-right={more.right || undefined}
      tabIndex={scrolls ? 0 : undefined}
      role={scrolls ? "region" : undefined}
      aria-label={scrolls ? `${label}, scrolls sideways` : undefined}
    >
      {/* A minimum width: on a phone the table scrolls instead of squeezing words to a letter per line. */}
      <table aria-label={label} className={cx("w-full min-w-[600px] border-collapse text-left text-[13.5px]", className)}>
        {children}
      </table>
    </div>
  );
}

export function Th({ children, className, ...rest }: ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th scope="col" className={cx("border-b border-rule px-4 py-2.5 text-[12.5px] font-medium text-muted whitespace-nowrap", className)} {...rest}>
      {children}
    </th>
  );
}

export function Td({ children, className, ...rest }: TdHTMLAttributes<HTMLTableCellElement>) {
  return (
    <td className={cx("border-b border-rule px-4 py-3 align-top", className)} {...rest}>
      {children}
    </td>
  );
}
