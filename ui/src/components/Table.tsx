import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject, type ThHTMLAttributes, type TdHTMLAttributes } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { cx } from "./ui/primitives";
import { useReducedMotion } from "./ui/icons";

/**
 * Dense, readable tables. Rows never blur; only the panel around them does.
 *
 * On a phone (narrower than 768 px) each row becomes a card: the `primary`
 * cell is its title, every other cell sits under it with its column name
 * beside it, and the `actions` cell goes last, full width. The column names
 * come from the header cells, so a page writes its table once and gets both
 * looks. The same markup stays a real table, so screen readers keep rows and
 * columns. See `.table-cards` in index.css.
 *
 * `cards={false}` keeps the table on every screen size, for the rare table
 * where a card makes no sense. A table too wide for its box then scrolls
 * sideways inside it, never the page, and the edge with more columns behind
 * it fades out, so a cut-off column reads as "scroll for more" rather than as
 * broken. The scroll box can then be focused and scrolled with the arrow keys.
 * The scroll box is `relative` so absolutely positioned text inside (the
 * visually hidden column names) is clipped with it instead of stretching the page.
 */
export function Table({ label, children, className, cards = true }: { label: string; children: ReactNode; className?: string; cards?: boolean }) {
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
  useColumnLabels(box, cards);
  const scrolls = more.left || more.right;
  return (
    <div
      ref={box}
      className={cx("table-scroll relative overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--focus)]", cards && "table-cards")}
      data-more-left={more.left || undefined}
      data-more-right={more.right || undefined}
      tabIndex={scrolls ? 0 : undefined}
      role={scrolls ? "region" : undefined}
      aria-label={scrolls ? `${label}, scrolls sideways` : undefined}
    >
      {/* A minimum width: where it stays a table, it scrolls instead of squeezing words to a letter per line. */}
      <table aria-label={label} className={cx("w-full min-w-[600px] border-collapse text-left text-[13.5px]", className)}>
        {children}
      </table>
    </div>
  );
}

/**
 * Give every body cell its column's name (`data-label`), which the card look
 * shows beside the value. A header cell's `data-card-label` wins over its
 * text, and an empty one (an actions column) gives no name. Rows added later,
 * such as after a refetch, are labelled as they arrive.
 */
function useColumnLabels(box: RefObject<HTMLDivElement | null>, on: boolean) {
  useLayoutEffect(() => {
    const table = box.current?.querySelector("table");
    if (!on || !table) return;
    const label = () => {
      const names = [...table.querySelectorAll<HTMLTableCellElement>("thead th")].map((th) => (th.dataset.cardLabel ?? th.textContent ?? "").trim());
      for (const row of table.querySelectorAll<HTMLTableRowElement>("tbody tr")) {
        [...row.cells].forEach((cell, i) => {
          const name = names[i];
          if (name && cell.dataset.label !== name) cell.dataset.label = name;
          else if (!name && cell.dataset.label) delete cell.dataset.label;
        });
      }
    };
    label();
    if (typeof MutationObserver === "undefined") return;
    const watch = new MutationObserver(label);
    watch.observe(table, { childList: true, subtree: true });
    return () => watch.disconnect();
  }, [box, on]);
}

/** `cardLabel`: the column's name on a phone card, when the header text isn't it (or "" for none). */
export function Th({ children, className, cardLabel, ...rest }: ThHTMLAttributes<HTMLTableCellElement> & { cardLabel?: string }) {
  return (
    <th scope="col" data-card-label={cardLabel} className={cx("border-b border-rule px-4 py-2.5 text-[12.5px] font-medium text-muted whitespace-nowrap", className)} {...rest}>
      {children}
    </th>
  );
}

/**
 * `primary`: the cell that names the row, the title of its phone card.
 * `actions`: the row's buttons, last and full width on a phone card.
 */
export function Td({ children, className, primary, actions, ...rest }: TdHTMLAttributes<HTMLTableCellElement> & { primary?: boolean; actions?: boolean }) {
  return (
    <td data-primary={primary || undefined} data-actions={actions || undefined} className={cx("border-b border-rule px-4 py-3 align-top", className)} {...rest}>
      {/* One box for the value, so a card puts all of it beside the column name. */}
      <div className="td-value">{children}</div>
    </td>
  );
}

/**
 * A row deleted from a list leaves visibly: `exit(key)` marks it (give the row
 * the `row-out` class while `leaving(key)`), it slides out and fades, and then
 * it is dropped from the cached list and the list is fetched again. With
 * reduced motion it goes at once.
 */
export function useRowExit<T>(queryKey: readonly unknown[], keyOf: (row: T) => string) {
  const queryClient = useQueryClient();
  const reduced = useReducedMotion();
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const keyRef = useRef({ queryKey, keyOf });
  keyRef.current = { queryKey, keyOf };
  const exit = useCallback(
    (key: string) => {
      setGone((g) => new Set(g).add(key));
      window.setTimeout(
        () => {
          const { queryKey: qk, keyOf: k } = keyRef.current;
          queryClient.setQueryData<T[]>(qk, (rows) => rows?.filter((r) => k(r) !== key));
          setGone((g) => {
            const next = new Set(g);
            next.delete(key);
            return next;
          });
          queryClient.invalidateQueries({ queryKey: qk });
        },
        reduced ? 0 : 320,
      );
    },
    [queryClient, reduced],
  );
  return { leaving: (key: string) => gone.has(key), exit };
}
